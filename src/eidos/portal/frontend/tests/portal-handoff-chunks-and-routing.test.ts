// @vitest-environment jsdom
import * as React from "react";
import { act } from "react";
import { afterEach, describe, expect, it, test, vi } from "vitest";
import { App, isEntityInTabCollection, projectPortalData, resolveTabForEntityId } from "@/App";
import { MarkdownRenderer } from "@/components/ui/MarkdownRenderer";
import { Sheet } from "@/components/ui/sheet";
import { SpecReader } from "@/components/ui/SpecReader";
import { ArchitectureView } from "@/components/views/ArchitectureView";
import { BusinessView } from "@/components/views/BusinessView";
import { CatalogView } from "@/components/views/CatalogView";
import { DeltasView } from "@/components/views/DeltasView";
import { DesignView } from "@/components/views/DesignView";
import { ExplorationsView } from "@/components/views/ExplorationsView";
import { HomeView } from "@/components/views/HomeView";
import { MemoryView } from "@/components/views/MemoryView";
import { _resetBodyScrollLockForTests, useBodyScrollLock } from "@/hooks/useBodyScrollLock";
import { EntityLabelProvider } from "@/lib/presentation";
import {
  getSpecPathById,
  hasSpecBodyOrChunk,
  loadSpecChunk,
  registerSpecChunks,
  useResolvedSpecBody,
} from "@/lib/specChunks";
import {
  SPEC_NAV_EVENT,
  isSpecDocumentPath,
  looksLikeSpecId,
  requestSpecNavigation,
  resolveRelativeSpecPath,
  resolveSpecTarget,
  type SpecNavDetail,
} from "@/lib/specNav";
import type { PortalData, SpecItem } from "@/types";
import {
  flushUi,
  makePortalData,
  makeSpecItem,
  mountElement,
  unmountAllMounted,
  waitUi,
} from "./helpers";

vi.mock("@/lib/mermaid", async () => {
  const { createMermaidMockModule } = await import("./helpers");
  return createMermaidMockModule();
});

function makeMinimalPortalData(): PortalData {
  return makePortalData({
    overview: {
      total_specs: 4,
      valid_specs: 3,
      is_clean: false,
      components_count: 1,
      system_id: "SYS-DEMO",
      system_title: "Demo System",
    },
    validation: {
      is_clean: false,
      total_docs: 4,
      valid_docs: 3,
      warning_count: 0,
      schema_errors: {
        "architecture/components/orphan-ledger.md": ["Missing required container"],
      },
      broken_references: [],
      warnings: [],
    },
    governance_health: undefined,
    memory_audit: undefined,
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
        description: "# Container: Billing Service\n",
      },
    ],
    contracts: [
      {
        id: "CTR-LEDGER-API",
        title: "Ledger API",
        protocol: "rest_http",
        container: "CNT-BILLING",
        specification_file: "openapi/ledger.yaml",
        description: "# Contract: Ledger API\n",
      },
    ],
    diagrams: {
      c4_context: "graph TD\n  SYS[Demo]",
      c4_containers: "graph TD\n  CNT_BILLING[Billing]",
      c4_components: { "CNT-BILLING": "graph TD\n  CNT_BILLING[Billing]" },
    },
    specs: [
      makeSpecItem({
        id: "CNT-BILLING",
        title: "Billing Service",
        type: "tech/container",
        path: "architecture/containers/billing.md",
        body: "",
        body_chunk: "specs/CNT-BILLING.json",
      }),
      makeSpecItem({
        id: "CTR-LEDGER-API",
        title: "Ledger API",
        type: "tech/contract",
        path: "architecture/contracts/ledger-api.md",
        body: "",
        body_chunk: "specs/CTR-LEDGER-API.json",
      }),
      makeSpecItem({
        id: "CMP-ORPHAN-LEDGER",
        title: "Orphan Ledger",
        type: "tech/component",
        path: "architecture/components/orphan-ledger.md",
        body: "# Component: Orphan Ledger\n",
      }),
    ],
  });
}

describe("Track 3D portal handoff, pure chunk hydration, and validation routing", () => {
  afterEach(async () => {
    await unmountAllMounted();
    delete (window as { __EIDOS_DATA__?: PortalData }).__EIDOS_DATA__;
    window.history.replaceState(null, "", "#/");
    registerSpecChunks([]);
    document.body.style.overflow = "";
    _resetBodyScrollLockForTests();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("P1: clicking a Contract pill inside a deep-linked Container Inspector keeps the Contract drawer open", async () => {
    const data = makeMinimalPortalData();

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

    await mountElement(React.createElement(Harness));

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
      body: "# Billing Loaded\n",
    });
    const loaded1 = await p1;
    expect(loaded1?.body).toBe("# Billing Loaded\n");

    const projected = projectPortalData({
      ...data,
      specs: data.specs.map((s) =>
        s.id === "CNT-BILLING" ? { ...s, body: loaded1!.body } : s
      ),
    });
    expect(projected.components[0].description).toBe("# Container: Billing Service\n");

    // Chunk 2 must NOT have been cancelled by projectPortalData!
    resolvers.get("./specs/CTR-LEDGER-API.json")!({
      id: "CTR-LEDGER-API",
      body: "# Ledger Loaded\n",
    });
    const loaded2 = await p2;
    expect(loaded2?.body).toBe("# Ledger Loaded\n");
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

    try {
      const { container } = await mountElement(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(HomeView, {
            data,
            onNavigate: () => {},
          })
        )
      );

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
        target: "architecture/components/orphan-ledger.md",
        mode: "reader",
      });
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, listener);
    }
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
          body: "# Loaded Chunk Body\n",
        }),
      })
    );
    vi.stubGlobal("fetch", fetchMock);
    (window as any).__EIDOS_DATA__ = staticData;
    window.history.replaceState(null, "", "#/catalog/CNT-BILLING");

    try {
      await mountElement(
        React.createElement(React.StrictMode, null, React.createElement(App))
      );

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
      await unmountAllMounted();
      delete (window as any).__EIDOS_DATA__;
      window.history.replaceState(null, "", "#/");
    }
  });

  test("INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION: resolveTabForEntityId and App SPEC_NAV_EVENT route all entity prefixes, INV-*/DEC-* reader xrefs, and lowercase inline xrefs cleanly", async () => {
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

    const invPfx = "INV";
    const demoInvId = `${invPfx}-DEMO-RULE-1`;
    const fixture = makePortalData({
      overview: { system_id: "SYS-ACME", system_title: "Acme Commerce Platform", components_count: 1 },
      specs: [
        makeSpecItem({ id: "CMP-LEDGER", title: "Ledger Engine", type: "tech/component", path: "eidos/architecture/components/ledger.md" }),
      ],
      components: [
        {
          id: "CNT-BILLING",
          title: "Billing Service",
          container_type: "service",
          runtime: "Python",
          source_path: "src/billing",
          internal_components: [{ id: "CMP-LEDGER", title: "Ledger Engine", responsibility: "Records rows." }],
          dependencies: {},
          contracts: {},
        },
      ],
      policies: [{ id: "POL-SEC", title: "Security Policy", category: "security", severity: "blocking" }],
      invariants: [
        {
          id: demoInvId,
          rule: "Totals must be non-negative",
          category: "security",
          source_type: "policy (POL-SEC)",
          test_binding: "tests/test_billing.py::test_totals",
        },
      ],
      decisions: [
        {
          id: "DEC-LEDGER-SERIAL",
          title: "Serializable Ledger Writes",
          decision: "Use strict serializable transactions.",
          rationale: "Consistency.",
          source_id: "CMP-LEDGER",
          source_entity: "CMP-LEDGER",
        },
      ],
      flows: [
        {
          id: "FLOW-CHECKOUT",
          title: "Checkout Flow",
          flow_type: "client_internal",
          steps: [{ step: 1, title: "Review Cart", action: "Submit order" }],
        },
      ],
    });
    window.__EIDOS_DATA__ = fixture;
    window.history.replaceState(null, "", "#/catalog/CMP-LEDGER");

    const warnSpy = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    await mountElement(React.createElement(App));
    await act(async () => {
      await Promise.resolve();
    });

    // FLOW-CHECKOUT absent from specs[] still routes via raw entity ID fallback
    await act(async () => {
      requestSpecNavigation("FLOW-CHECKOUT");
    });
    expect(window.location.hash).toBe("#/design/FLOW-CHECKOUT");

    // DEC-* owned by CMP-LEDGER routes to architecture owner
    await act(async () => {
      requestSpecNavigation("DEC-LEDGER-SERIAL");
    });
    expect(window.location.hash).toBe("#/architecture/CMP-LEDGER");

    // Reader navigation for INV-* and DEC-* routes out of catalog instead of dead-ending
    window.history.replaceState(null, "", "#/catalog/CMP-LEDGER");
    await act(async () => {
      requestSpecNavigation(demoInvId, { mode: "reader" });
    });
    expect(window.location.hash).toContain("#/business");
    expect(window.location.hash).not.toContain("#/catalog/");

    await act(async () => {
      requestSpecNavigation("DEC-LEDGER-SERIAL", { mode: "reader" });
    });
    expect(window.location.hash).not.toContain("#/catalog/DEC-LEDGER-SERIAL");

    // RD-7: lowercase inline entity xrefs (dec-*) route cleanly without warning
    await act(async () => {
      window.dispatchEvent(new CustomEvent(SPEC_NAV_EVENT, { detail: { target: "dec-demo-1" } }));
    });
    expect(warnSpy).not.toHaveBeenCalledWith(expect.stringContaining("dec-demo-1"));
    expect(window.location.hash.toUpperCase()).toContain("DEC-DEMO-1");
  });

  test("INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION: App selection.nonce is strictly monotonic under frozen Date.now() and CatalogView onFocusHandled does not cancel in-flight loadSpecChunk hydration", async () => {
    const fixture = makePortalData({
      overview: { system_id: "SYS-ACME", system_title: "Acme Commerce Platform" },
      specs: [
        makeSpecItem({
          id: "CAP-INVOICING",
          title: "Automated Invoicing",
          type: "product/capability",
          path: "eidos/domains/commerce/capabilities/invoicing.md",
          body: "# Automated Invoicing\n",
        }),
        makeSpecItem({
          id: "POL-RETENTION",
          title: "Data Retention Policy",
          type: "product/policy",
          path: "eidos/policies/retention.md",
          frontmatter: { category: "compliance" },
          body: "",
          body_chunk: "specs/pol-retention.json",
        }),
      ],
      policies: [
        {
          id: "POL-RETENTION",
          title: "Data Retention Policy",
          category: "compliance",
          severity: "blocking",
          invariants: [],
        },
      ],
    });

    vi.spyOn(Date, "now").mockReturnValue(1_700_000_000_000);
    const origScrollIntoView = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = vi.fn();
    let fetchCalls = 0;
    let resolveChunkFetch!: (res: Response) => void;
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith("specs/pol-retention.json")) {
          fetchCalls += 1;
          return new Promise<Response>((resolve) => {
            resolveChunkFetch = resolve;
          });
        }
        return Promise.reject(new Error(`Unexpected fetch: ${url}`));
      }),
    );

    try {
      window.__EIDOS_DATA__ = fixture;
      window.history.replaceState(null, "", "#/catalog/POL-RETENTION");

      const { container } = await mountElement(React.createElement(App));
      expect(fetchCalls).toBe(1);

      const capBtn = Array.from(container.querySelectorAll("button")).find((b) =>
        b.textContent?.includes("Automated Invoicing"),
      )!;
      expect(capBtn).toBeDefined();
      await act(async () => {
        capBtn.click();
      });
      expect(container.textContent).toContain("Automated Invoicing");

      await act(async () => {
        requestSpecNavigation("POL-RETENTION", { mode: "reader" });
      });
      expect(window.location.hash).toBe("#/catalog/POL-RETENTION");

      await act(async () => {
        resolveChunkFetch({
          ok: true,
          json: async () => ({
            id: "POL-RETENTION",
            body: "# Data Retention Policy\n\n## Ephemeral Purge Window\nPurge ephemeral audit buffers after 90 days.\n",
            frontmatter: { severity: "blocking" },
          }),
        } as Response);
      });
      await waitUi(40);
      expect(container.textContent).toContain("Purge ephemeral audit buffers after 90 days.");

      await act(async () => {
        requestSpecNavigation("POL-RETENTION");
      });
      await waitUi(40);
      expect(window.location.hash).toBe("#/business/POL-RETENTION");
      expect(fetchCalls).toBe(1);
      expect(document.body.textContent).toContain("Purge ephemeral audit buffers after 90 days.");
    } finally {
      Element.prototype.scrollIntoView = origScrollIntoView;
    }
  });

  test("specChunks lifecycle: hasSpecBodyOrChunk, generation epoch discards stale fetches, and useResolvedSpecBody resets frontmatter without leaking previous spec", async () => {
    const specs: SpecItem[] = [
      makeSpecItem({ id: "SPEC-EMPTY", title: "Empty Spec", path: "eidos/domains/empty.md", body: "" }),
      makeSpecItem({
        id: "SPEC-A",
        title: "Spec A",
        path: "eidos/domains/a.md",
        frontmatter: { id: "SPEC-A", owner: "Team A" },
        body: "# Spec A Body\n",
      }),
      makeSpecItem({
        id: "SPEC-B",
        title: "Spec B",
        path: "eidos/domains/b.md",
        frontmatter: { id: "SPEC-B" },
        body: "",
        body_chunk: "specs/SPEC-B.json",
      }),
      makeSpecItem({
        id: "SPEC-CHUNKLESS",
        title: "Chunkless Spec",
        path: "eidos/domains/chunkless.md",
        frontmatter: { id: "SPEC-CHUNKLESS" },
        body: "",
      }),
    ];
    registerSpecChunks(specs);

    expect(hasSpecBodyOrChunk("SPEC-EMPTY", "")).toBe(false);
    expect(hasSpecBodyOrChunk("SPEC-A", "")).toBe(true);
    expect(hasSpecBodyOrChunk("SPEC-B", "")).toBe(true);
    expect(hasSpecBodyOrChunk("SPEC-UNKNOWN", "# Inline")).toBe(true);
    expect(hasSpecBodyOrChunk("SPEC-UNKNOWN", "")).toBe(false);

    let resolveB!: (val: Response) => void;
    vi.stubGlobal(
      "fetch",
      vi.fn(
        () =>
          new Promise<Response>((res) => {
            resolveB = res;
          }),
      ),
    );

    const observed: Array<{ specId: string; body: string; owner?: unknown; loading: boolean }> = [];
    function Probe({ specId, inlineBody }: { specId: string; inlineBody?: string }) {
      const res = useResolvedSpecBody(specId, inlineBody);
      observed.push({
        specId,
        body: res.body,
        owner: res.frontmatter?.owner,
        loading: res.loading,
      });
      return React.createElement("div", null, JSON.stringify(res.frontmatter ?? null));
    }

    const { container, rerender } = await mountElement(React.createElement(Probe, { specId: "SPEC-A" }));
    expect(observed[observed.length - 1]).toEqual({
      specId: "SPEC-A",
      body: "# Spec A Body\n",
      owner: "Team A",
      loading: false,
    });

    // Switch to pending chunked SPEC-B -> NO render for SPEC-B may observe SPEC-A's body/frontmatter
    await rerender(React.createElement(Probe, { specId: "SPEC-B", inlineBody: "" }));
    const pendingRenders = observed.filter((r) => r.specId === "SPEC-B");
    expect(pendingRenders.length).toBeGreaterThanOrEqual(1);
    for (const r of pendingRenders) {
      expect(r.body).toBe("");
      expect(r.owner).toBeUndefined();
      expect(r.loading).toBe(true);
    }

    await act(async () => {
      resolveB({
        ok: true,
        json: async () => ({ id: "SPEC-B", body: "# Spec B Loaded\n", frontmatter: { id: "SPEC-B", owner: "Team B" } }),
      } as unknown as Response);
    });
    expect(observed[observed.length - 1]).toEqual({
      specId: "SPEC-B",
      body: "# Spec B Loaded\n",
      owner: "Team B",
      loading: false,
    });

    // Switch to chunkless spec -> frontmatter from SPEC-B must NOT leak (Bug 7.7)
    await rerender(React.createElement(Probe, { specId: "SPEC-CHUNKLESS", inlineBody: "" }));
    expect(container.textContent).not.toContain("Team B");
    expect(observed[observed.length - 1].owner).toBeUndefined();

    // Generation epoch discards stale in-flight chunk fetches after live reload
    let resolveStale!: (val: unknown) => void;
    const staleFetch = vi.fn().mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveStale = resolve;
        }),
    );
    vi.stubGlobal("fetch", staleFetch);
    registerSpecChunks([
      makeSpecItem({ id: "CAP-STALE", body: "", body_chunk: "specs/cap-stale.json", frontmatter: { status: "draft" } }),
    ]);

    let latestBody: string | undefined;
    function StaleProbe() {
      const res = useResolvedSpecBody("CAP-STALE", undefined);
      latestBody = res.body;
      return React.createElement("div", null, res.body || "loading");
    }
    await rerender(React.createElement(StaleProbe));
    await waitUi(20);
    expect(staleFetch).toHaveBeenCalledTimes(1);

    await act(async () => {
      registerSpecChunks([
        makeSpecItem({ id: "CAP-STALE", body: "# Fresh Live Body\n", frontmatter: { status: "active" } }),
      ]);
    });
    expect(latestBody).toBe("# Fresh Live Body\n");

    resolveStale({
      ok: true,
      json: async () => ({ body: "# Stale Chunk Body\n", frontmatter: { status: "stale" } }),
    });
    await waitUi(40);
    expect(latestBody).toBe("# Fresh Live Body\n");
  });

  test("specNav path resolution: rooted links, %23 encoded filenames, '..' popping, percent decoding, underscore IDs, and sourcePath disambiguation", () => {
    expect(looksLikeSpecId("CAP-AUTH_V2")).toBe(true);
    expect(looksLikeSpecId("DOM-USER_AUTH")).toBe(true);

    // Single-slash rooted spec links accepted; protocol-relative / backslash / C0 rejected
    expect(isSpecDocumentPath("/eidos/domains/billing/capabilities/billing.md")).toBe(true);
    expect(isSpecDocumentPath("/eidos/architecture/containers/api.md#overview")).toBe(true);
    expect(isSpecDocumentPath("relative/spec.md")).toBe(true);
    expect(isSpecDocumentPath("//evil.example/spec.md")).toBe(false);
    expect(isSpecDocumentPath("//evil.example/eidos/spec.md")).toBe(false);
    expect(isSpecDocumentPath("/\\evil.example/spec.md")).toBe(false);
    expect(isSpecDocumentPath("\\\\evil.example/spec.md")).toBe(false);
    expect(isSpecDocumentPath("/\t/evil.example/spec.md")).toBe(false);
    expect(isSpecDocumentPath("https://evil.example/spec.md")).toBe(false);
    expect(isSpecDocumentPath("#section-anchor")).toBe(false);

    // D8(1): %23 filenames resolve cleanly because #fragment is split before decoding
    const hashSpecs = [
      { id: "DOM-BILLING", path: "eidos/domains/billing/domain.md" },
      { id: "CAP-HASH-1", path: "eidos/domains/billing/capabilities/cap #1.md" },
      { id: "DOM-IDENTITY", path: "eidos/domains/identity/domain.md" },
      { id: "CAP-SPACE", path: "eidos/domains/my area/cap one.md" },
    ];
    expect(isSpecDocumentPath("../capabilities/cap%20%231.md")).toBe(true);
    expect(isSpecDocumentPath("./capabilities/cap%20%231.md#Overview")).toBe(true);
    expect(
      resolveRelativeSpecPath("./capabilities/cap%20%231.md#Overview", "eidos/domains/billing/domain.md"),
    ).toBe("eidos/domains/billing/capabilities/cap #1.md");
    expect(resolveSpecTarget(hashSpecs, "./capabilities/cap%20%231.md", "eidos/domains/billing/domain.md")?.id).toBe("CAP-HASH-1");
    expect(resolveSpecTarget(hashSpecs, "./capabilities/cap%20%231.md#section", "eidos/domains/billing/domain.md")?.id).toBe("CAP-HASH-1");
    expect(resolveSpecTarget(hashSpecs, "../capabilities/cap%20%231.md", "eidos/domains/billing/notes/a.md")?.id).toBe("CAP-HASH-1");

    // Bug 67: '..' popping & percent-encoded paths (malformed encoding fails safely)
    expect(resolveSpecTarget(hashSpecs, "domains/identity/../billing/domain.md")?.id).toBe("DOM-BILLING");
    expect(resolveSpecTarget(hashSpecs, "domains/billing/sub/../../identity/domain.md#sec")?.id).toBe("DOM-IDENTITY");
    expect(resolveSpecTarget(hashSpecs, "domains%2Fbilling%2Fdomain.md")?.id).toBe("DOM-BILLING");
    expect(resolveSpecTarget(hashSpecs, "domains/my%20area/cap%20one.md")?.id).toBe("CAP-SPACE");
    expect(resolveSpecTarget(hashSpecs, "domains/%E0%A4%A/broken.md")).toBeUndefined();

    // Bug 36 (unit): mismatched eidos/ prefix, root-escape guards, and omitted sourcePath backwards compat
    const specs = [
      { id: "SYS-ACME", path: "eidos/system.md" },
      { id: "DOM-AUTH", path: "eidos/domains/auth/domain.md" },
      { id: "DOM-BILLING", path: "eidos/domains/billing/domain.md" },
      { id: "CAP-REFUNDS", path: "eidos/domains/billing/capabilities/refunds.md" },
      { id: "CAP-AUTH-REFUNDS", path: "eidos/domains/auth/capabilities/refunds.md" },
      { id: "DS-WEB", path: "eidos/design/systems/web/system.md" },
    ];
    expect(resolveSpecTarget(specs, "../domain.md", "eidos/domains/billing/capabilities/invoices.md")?.id).toBe("DOM-BILLING");
    expect(resolveSpecTarget(specs, "../system.md#tokens", "eidos/design/systems/web/components/button.md")?.id).toBe("DS-WEB");
    expect(resolveSpecTarget(specs, "../system.md", "eidos/architecture/system-architecture.md")?.id).toBe("SYS-ACME");
    expect(resolveSpecTarget(specs, "refunds.md", "eidos/domains/billing/capabilities/invoices.md")?.id).toBe("CAP-REFUNDS");
    expect(resolveSpecTarget(specs, "../domain.md", "domains/billing/capabilities/invoices.md")?.id).toBe("DOM-BILLING");
    expect(resolveSpecTarget(specs, "../../../system.md", "domains/billing/capabilities/invoices.md")?.id).toBe("SYS-ACME");
    expect(resolveSpecTarget([{ id: "DOM-BILLING", path: "domains/billing/domain.md" }], "../domain.md", "eidos/domains/billing/capabilities/invoices.md")?.id).toBe("DOM-BILLING");
    expect(resolveSpecTarget(specs, "../system.md", "eidos/design/systems/mobile/components/card.md")).toBeUndefined();
    expect(resolveSpecTarget(specs, "../system.md", "eidos/system.md")).toBeUndefined();
    expect(resolveSpecTarget([{ id: "SYS-ACME", path: "system.md" }], "../system.md", "eidos/system.md")).toBeUndefined();
    expect(resolveSpecTarget(specs, "../../../../../../eidos/system.md", "eidos/domains/billing/capabilities/invoices.md")).toBeUndefined();
    expect(resolveSpecTarget(specs, "../../../../eidos/system.md", "eidos/domains/billing/capabilities/invoices.md")?.id).toBe("SYS-ACME");
    expect(resolveSpecTarget(specs, "domains/auth/domain.md", "eidos/domains/billing/capabilities/invoices.md")?.id).toBe("DOM-AUTH");
    expect(resolveSpecTarget(specs, "../system.md")?.id).toBe("SYS-ACME");
  });

  test("Bug 36 (UI) & D20(1): SpecReader, MarkdownRenderer, CatalogView, and App wire sourcePath end-to-end and sync window.location.hash", async () => {
    const data = makePortalData({
      overview: { system_id: "SYS-ACME", system_title: "Acme Commerce Platform" },
      domains: [
        { id: "DOM-AUTH", title: "Auth Domain", mission: "Auth.", path: "eidos/domains/auth/domain.md" },
        { id: "DOM-BILLING", title: "Billing Domain", mission: "Billing.", path: "eidos/domains/billing/domain.md" },
      ],
      design_systems: [{ id: "DS-WEB", title: "Web Design System", tokens: {} }],
      specs: [
        makeSpecItem({ id: "SYS-ACME", title: "Acme Commerce Platform", type: "product/system", path: "eidos/system.md", body: "# Acme Commerce Platform\n" }),
        makeSpecItem({ id: "DOM-AUTH", title: "Auth Domain", type: "product/domain", path: "eidos/domains/auth/domain.md", body: "# Auth Domain\n" }),
        makeSpecItem({ id: "DOM-BILLING", title: "Billing Domain", type: "product/domain", path: "eidos/domains/billing/domain.md", body: "# Billing Domain\n" }),
        makeSpecItem({
          id: "CAP-INVOICES",
          title: "Invoice Generation",
          type: "product/capability",
          path: "eidos/domains/billing/capabilities/invoices.md",
          frontmatter: { id: "CAP-INVOICES", title: "Invoice Generation", domain: "../domain.md" },
          body: "# Invoice Generation\n\nBelongs to [../domain.md](../domain.md).",
        }),
        makeSpecItem({ id: "DS-WEB", title: "Web Design System", type: "design/system", path: "eidos/design/systems/web/system.md", body: "# Web Design System\n" }),
        makeSpecItem({
          id: "UIC-BUTTON",
          title: "Action Button",
          type: "design/ui-component",
          path: "eidos/design/systems/web/components/button.md",
          frontmatter: { id: "UIC-BUTTON", title: "Action Button", design_system: "../system.md" },
          body: "# Action Button\n\nStyled by [../system.md](../system.md) tokens.",
        }),
      ],
    });
    const capInvoices = data.specs.find((s) => s.id === "CAP-INVOICES")!;
    const uicButton = data.specs.find((s) => s.id === "UIC-BUTTON")!;

    // 1. SpecReader passes sourcePath on frontmatter & body xref click
    const navCalls: Array<[string, string | undefined]> = [];
    const { container, rerender } = await mountElement(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(SpecReader, {
          spec: capInvoices,
          onNavigateDoc: (target, sourcePath) => navCalls.push([target, sourcePath]),
        }),
      ),
    );
    await waitUi(40);
    const domainBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Domain:"),
    )!;
    expect(domainBtn.textContent).toContain("Domain: Billing Domain");
    expect(domainBtn.textContent).not.toContain("Auth Domain");
    const xrefAnchor = container.querySelector<HTMLAnchorElement>('a[data-spec-ref="../domain.md"]')!;
    expect(xrefAnchor.textContent).toBe("Billing Domain");
    await act(async () => {
      domainBtn.click();
      xrefAnchor.click();
    });
    expect(navCalls).toEqual([
      ["../domain.md", "eidos/domains/billing/capabilities/invoices.md"],
      ["../domain.md", "eidos/domains/billing/capabilities/invoices.md"],
    ]);

    // 2. Standalone MarkdownRenderer dispatches SPEC_NAV_EVENT with sourcePath
    const dispatched: SpecNavDetail[] = [];
    const onNavEvent = (e: Event) => dispatched.push((e as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, onNavEvent);
    try {
      await rerender(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(MarkdownRenderer, {
            specId: uicButton.id,
            sourcePath: uicButton.path,
            content: uicButton.body || "",
          }),
        ),
      );
      await waitUi(40);
      const sysAnchor = container.querySelector<HTMLAnchorElement>('a[data-spec-ref="../system.md"]')!;
      expect(sysAnchor.textContent).toBe("Web Design System");
      await act(async () => {
        sysAnchor.click();
      });
      expect(dispatched).toContainEqual({
        target: "../system.md",
        sourcePath: "eidos/design/systems/web/components/button.md",
      });
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, onNavEvent);
    }

    // 3. CatalogView resolves in-reader relative xref, List View section labels, and syncs window.location.hash (D20(1))
    window.history.replaceState(null, "", "#/catalog/UIC-BUTTON");
    await rerender(
      React.createElement(
        EntityLabelProvider,
        { data },
        React.createElement(CatalogView, { data, focusSpecId: "UIC-BUTTON", focusNonce: 1 }),
      ),
    );
    await waitUi(40);
    const catSysAnchor = container.querySelector<HTMLAnchorElement>('a[data-spec-ref="../system.md"]')!;
    expect(catSysAnchor.textContent).toBe("Web Design System");
    await act(async () => {
      catSysAnchor.click();
    });
    await waitUi(40);
    expect(container.querySelector("#catalogDocsReader article h1")?.textContent).toBe("Web Design System");
    expect(window.location.hash).toBe("#/catalog/DS-WEB");

    const listBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "List",
    )!;
    await act(async () => {
      listBtn.click();
    });
    const tableText = container.querySelector("#specsTreeGridTable")?.textContent || "";
    expect(tableText).toContain("Invoice Generation");
    expect(tableText).toContain("Billing Domain");
    expect(tableText).toContain("Action Button");
    expect(tableText).toContain("Web Design System");

    // 4. App shell SPEC_NAV_EVENT listener honors sourcePath
    await unmountAllMounted();
    window.__EIDOS_DATA__ = data;
    await mountElement(React.createElement(App));
    await flushUi();

    await act(async () => {
      requestSpecNavigation("../system.md", { sourcePath: "eidos/design/systems/web/components/button.md" });
    });
    expect(window.location.hash).toBe("#/design/DS-WEB");

    await act(async () => {
      requestSpecNavigation("../domain.md#rules", { sourcePath: "eidos/domains/billing/capabilities/invoices.md" });
    });
    expect(window.location.hash).toBe("#/business/DOM-BILLING");
  });

  test("getSpecPathById, MarkdownRenderer fallback, and ALL 6 non-Catalog drawers forward sourcePath for relative xrefs", async () => {
    const data = makePortalData({
      overview: { system_id: "SYS-ACME", system_title: "Acme Commerce Platform" },
      components: [
        {
          id: "CNT-CHECKOUT-API",
          title: "Checkout Service",
          container_type: "service",
          runtime: "Python 3.12",
          source_path: "src/checkout/",
          description: "# Checkout Service\n\nImplements [../../system.md](../../system.md) and delegates to [../components/payment-router.md](../components/payment-router.md).",
          internal_components: [
            {
              id: "CMP-PAYMENT-ROUTER",
              title: "Payment Router",
              responsibility: "Routes payments.",
              spec_path: "eidos/architecture/components/payment-router.md",
              description: "# Payment Router\n\nHosted inside [../containers/checkout.md](../containers/checkout.md) under [../../system.md](../../system.md).",
            },
          ],
          dependencies: {},
          contracts: { provides: ["CTR-CHECKOUT-HTTP"], consumes: [] },
        },
      ],
      contracts: [
        {
          id: "CTR-CHECKOUT-HTTP",
          title: "Checkout HTTP Interface",
          protocol: "rest_http",
          container: "CNT-CHECKOUT-API",
          specification_file: "contracts/checkout.yaml",
          description: "# Checkout HTTP Interface\n\nServed by [../containers/checkout.md](../containers/checkout.md).",
        },
      ],
      domains: [
        { id: "DOM-AUTH", title: "Auth Domain", mission: "Auth.", path: "eidos/domains/auth/domain.md" },
        {
          id: "DOM-BILLING",
          title: "Billing Domain",
          mission: "Billing.",
          path: "eidos/domains/billing/domain.md",
          body: "# Billing Domain\n\nPart of [../../system.md](../../system.md) with [./capabilities/invoices.md](./capabilities/invoices.md).",
        },
      ],
      capabilities: [
        {
          id: "CAP-INVOICES",
          title: "Invoice Generation",
          domain: "../domain.md",
          summary: "Invoices.",
          path: "eidos/domains/billing/capabilities/invoices.md",
          body: "# Invoice Generation\n\nBelongs to [../domain.md](../domain.md).",
        },
      ],
      personas: [
        {
          id: "PER-ARCHITECT",
          title: "Software Architect",
          role: "Architect",
          archetype: "architect",
          path: "eidos/personas/software-architect.md",
          body: "# Software Architect\n\nOversees [../system.md](../system.md).",
        },
      ],
      policies: [
        {
          id: "POL-BILLING-AUDIT",
          title: "Billing Audit Policy",
          category: "compliance",
          severity: "high",
          path: "eidos/policies/billing-audit.md",
          body: "# Billing Audit Policy\n\nGoverns [../domains/billing/domain.md](../domains/billing/domain.md) and [../system.md](../system.md).",
        },
      ],
      design_systems: [{ id: "DS-WEB", title: "Web Design System", tokens: {} }],
      ui_components: [
        {
          id: "UIC-BUTTON",
          title: "Action Button",
          design_system: "../system.md",
          body: "# Action Button\n\nStyled by [../system.md](../system.md) tokens.",
        },
      ],
      deltas: {
        proposed: [
          {
            id: "DLT-2026-001",
            title: "Add Billing Audit",
            kind: "feature",
            status: "proposed",
            path: "eidos/deltas/dlt-2026-001.md",
            motivation: "Audit trail.",
            mutations: [{ operation: "modify", target: "../domains/billing/domain.md", details: "Add rules." }],
            body: "# Add Billing Audit\n\nUpdates [../domains/billing/domain.md](../domains/billing/domain.md) and [../system.md](../system.md).",
          },
        ],
      },
      explorations: [
        {
          id: "EXP-2026-001",
          title: "Ledger Streaming Spike",
          status: "in_progress",
          hypothesis: "Streaming reduces latency.",
          path: "eidos/explorations/exp-2026-001.md",
          body: "# Ledger Streaming Spike\n\nEvaluates [../system.md](../system.md) throughput.",
        },
      ],
      memories: [
        {
          id: "MEM-CHECKOUT-1234",
          title: "Checkout Idempotency Note",
          category: "feedback",
          status: "active",
          summary: "Pass idempotency key.",
          freshness: "fresh",
          relative_path: "eidos/memory/mem-checkout-1234.md",
          body: "# Checkout Idempotency Note\n\nApplies to [../architecture/containers/checkout.md](../architecture/containers/checkout.md) in [../system.md](../system.md).",
        },
      ],
      specs: [
        makeSpecItem({ id: "SYS-ACME", title: "Acme Commerce Platform", type: "product/system", path: "eidos/system.md" }),
        makeSpecItem({ id: "DOM-AUTH", title: "Auth Domain", type: "product/domain", path: "eidos/domains/auth/domain.md" }),
        makeSpecItem({ id: "DOM-BILLING", title: "Billing Domain", type: "product/domain", path: "eidos/domains/billing/domain.md" }),
        makeSpecItem({ id: "CAP-INVOICES", title: "Invoice Generation", type: "product/capability", path: "eidos/domains/billing/capabilities/invoices.md" }),
        makeSpecItem({ id: "DS-WEB", title: "Web Design System", type: "design/system", path: "eidos/design/systems/web/system.md" }),
        makeSpecItem({ id: "UIC-BUTTON", title: "Action Button", type: "design/ui-component", path: "eidos/design/systems/web/components/button.md" }),
        makeSpecItem({ id: "PER-ARCHITECT", title: "Software Architect", type: "product/persona", path: "eidos/personas/software-architect.md" }),
        makeSpecItem({ id: "CNT-CHECKOUT-API", title: "Checkout Service", type: "tech/container", path: "eidos/architecture/containers/checkout.md" }),
        makeSpecItem({ id: "CMP-PAYMENT-ROUTER", title: "Payment Router", type: "tech/component", path: "eidos/architecture/components/payment-router.md" }),
        makeSpecItem({ id: "CTR-CHECKOUT-HTTP", title: "Checkout HTTP Interface", type: "tech/contract", path: "eidos/architecture/contracts/checkout-http.md" }),
        makeSpecItem({ id: "POL-BILLING-AUDIT", title: "Billing Audit Policy", type: "product/policy", path: "eidos/policies/billing-audit.md" }),
        makeSpecItem({ id: "DLT-2026-001", title: "Add Billing Audit", type: "delta/mutation", path: "eidos/deltas/dlt-2026-001.md" }),
        makeSpecItem({ id: "EXP-2026-001", title: "Ledger Streaming Spike", type: "tech/exploration", path: "eidos/explorations/exp-2026-001.md" }),
        makeSpecItem({ id: "MEM-CHECKOUT-1234", title: "Checkout Idempotency Note", type: "agent/memory", path: "eidos/memory/mem-checkout-1234.md" }),
      ],
    });

    registerSpecChunks(data.specs);
    expect(getSpecPathById("UIC-BUTTON")).toBe("eidos/design/systems/web/components/button.md");
    expect(getSpecPathById("CTR-CHECKOUT-HTTP")).toBe("eidos/architecture/contracts/checkout-http.md");

    const dispatched: SpecNavDetail[] = [];
    const onNav = (ev: Event) => dispatched.push((ev as CustomEvent<SpecNavDetail>).detail);
    window.addEventListener(SPEC_NAV_EVENT, onNav);

    const assertDrawerLink = async (href: string, expectedText: string, expectedSourcePath: string) => {
      const anchor = document.body.querySelector<HTMLAnchorElement>(`a[data-spec-ref="${href}"]`);
      expect(anchor, `expected anchor ${href}`).not.toBeNull();
      expect(anchor!.textContent).toBe(expectedText);
      dispatched.length = 0;
      await act(async () => {
        anchor!.click();
      });
      expect(dispatched).toContainEqual({ target: href, sourcePath: expectedSourcePath });
    };

    try {
      // MarkdownRenderer fallback via getSpecPathById
      const { rerender } = await mountElement(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(MarkdownRenderer, {
            specId: "UIC-BUTTON",
            content: "# Action Button\n\nStyled by [../system.md](../system.md) tokens.",
          }),
        ),
      );
      await waitUi(40);
      await assertDrawerLink("../system.md", "Web Design System", "eidos/design/systems/web/components/button.md");

      // Clear specChunks cache to prove ALL 6 non-Catalog views work standalone
      registerSpecChunks([]);
      expect(getSpecPathById("UIC-BUTTON")).toBeUndefined();

      for (const [selId, nonce, ref, label, srcPath] of [
        ["CAP-INVOICES", 1, "../domain.md", "Billing Domain", "eidos/domains/billing/capabilities/invoices.md"],
        ["DOM-BILLING", 2, "../../system.md", "Acme Commerce Platform", "eidos/domains/billing/domain.md"],
        ["POL-BILLING-AUDIT", 3, "../domains/billing/domain.md", "Billing Domain", "eidos/policies/billing-audit.md"],
        ["PER-ARCHITECT", 4, "../system.md", "Acme Commerce Platform", "eidos/personas/software-architect.md"],
      ] as const) {
        await rerender(
          React.createElement(
            EntityLabelProvider,
            { data },
            React.createElement(BusinessView, { data, initialSelectedId: selId, initialSelectedNonce: nonce }),
          ),
        );
        await waitUi(40);
        await assertDrawerLink(ref, label, srcPath);
      }

      await rerender(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(ArchitectureView, { data, initialComponentId: "CMP-PAYMENT-ROUTER", initialComponentNonce: 1 }),
        ),
      );
      await waitUi(50);
      await assertDrawerLink("../containers/checkout.md", "Checkout Service", "eidos/architecture/components/payment-router.md");
      await assertDrawerLink("../components/payment-router.md", "Payment Router", "eidos/architecture/containers/checkout.md");

      await rerender(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(ArchitectureView, { key: "arch-ctr", data, initialComponentId: "CTR-CHECKOUT-HTTP", initialComponentNonce: 2 }),
        ),
      );
      await waitUi(50);
      await assertDrawerLink("../containers/checkout.md", "Checkout Service", "eidos/architecture/contracts/checkout-http.md");

      await rerender(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(DesignView, { data, initialSelectedId: "UIC-BUTTON", initialSelectedNonce: 1 }),
        ),
      );
      await waitUi(40);
      await assertDrawerLink("../system.md", "Web Design System", "eidos/design/systems/web/components/button.md");

      await rerender(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(DeltasView, { data, initialDeltaId: "DLT-2026-001", initialDeltaNonce: 1 }),
        ),
      );
      await waitUi(40);
      await assertDrawerLink("../domains/billing/domain.md", "Billing Domain", "eidos/deltas/dlt-2026-001.md");
      await assertDrawerLink("../system.md", "Acme Commerce Platform", "eidos/deltas/dlt-2026-001.md");

      await rerender(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(ExplorationsView, { data, initialSelectedId: "EXP-2026-001", initialSelectedNonce: 1 }),
        ),
      );
      await waitUi(40);
      await assertDrawerLink("../system.md", "Acme Commerce Platform", "eidos/explorations/exp-2026-001.md");

      await rerender(
        React.createElement(
          EntityLabelProvider,
          { data },
          React.createElement(MemoryView, { data, initialSelectedId: "MEM-CHECKOUT-1234", initialSelectedNonce: 1 }),
        ),
      );
      await waitUi(40);
      await assertDrawerLink("../architecture/containers/checkout.md", "Checkout Service", "eidos/memory/mem-checkout-1234.md");
      await assertDrawerLink("../system.md", "Acme Commerce Platform", "eidos/memory/mem-checkout-1234.md");
    } finally {
      window.removeEventListener(SPEC_NAV_EVENT, onNav);
    }
  });

  test("C4: ref-counted useBodyScrollLock preserves active lock across closed Sheet mounts and stacked overlays", async () => {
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
        }),
      );
    }

    const { rerender } = await mountElement(
      React.createElement(Harness, { fullPage: false, sheetA: false, sheetB: false }),
    );
    expect(document.body.style.overflow).toBe("scroll");

    await rerender(React.createElement(Harness, { fullPage: true, sheetA: false, sheetB: false }));
    expect(document.body.style.overflow).toBe("hidden");

    await rerender(React.createElement(Harness, { fullPage: true, sheetA: true, sheetB: false }));
    expect(document.body.style.overflow).toBe("hidden");
    await rerender(React.createElement(Harness, { fullPage: true, sheetA: false, sheetB: false }));
    expect(document.body.style.overflow).toBe("hidden");

    await rerender(React.createElement(Harness, { fullPage: false, sheetA: true, sheetB: false }));
    expect(document.body.style.overflow).toBe("hidden");
    await rerender(React.createElement(Harness, { fullPage: false, sheetA: false, sheetB: true }));
    expect(document.body.style.overflow).toBe("hidden");

    await rerender(React.createElement(Harness, { fullPage: false, sheetA: false, sheetB: false }));
    expect(document.body.style.overflow).toBe("scroll");
  });
});

